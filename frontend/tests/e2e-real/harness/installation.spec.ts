/*
 * The harness every other real journey will trust. It starts, resets and cleans whole
 * installations, so a leak here would show up elsewhere as a product defect.
 *
 * Processes and ports are checked with `ps` and plain sockets, never with the harness's
 * own process search, which would share its blind spots.
 */
import { execFileSync, spawn, type ChildProcess } from "node:child_process";
import { createHash } from "node:crypto";
import { once } from "node:events";
import fs, {
  cpSync,
  existsSync,
  linkSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
  symlinkSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { syncBuiltinESMExports } from "node:module";
import { connect } from "node:net";
import { basename, dirname, join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { expect, test as base, type Page } from "@playwright/test";
import {
  clean,
  diagnose,
  observe,
  printerCommands,
  reset,
  restart,
  resume,
  start,
  stop,
  type Installation,
  type Observation,
} from "./installation.ts";
import { processesOf, signalTo } from "./processes.ts";
import { finish, leaveTraces, session } from "./journey.ts";
import { BACKEND, FRONTEND, PYTHON, databaseTemplate, prepare, webBundle } from "./prepared.ts";

const ADMIN = { username: "harness-owner", password: "harness-password" };
const CLI = join(FRONTEND, "tests/e2e-real/harness/cli.ts");

type Running = { pid: number; parent: number; command: string };

function running(): Running[] {
  const table = execFileSync("ps", ["-eo", "pid=,ppid=,stat=,args="], { encoding: "utf8" });
  return table.split("\n").flatMap((line) => {
    const [, pid, parent, stat, command] = /^\s*(\d+)\s+(\d+)\s+(\S+)\s+(.*)$/.exec(line) ?? [];
    return pid && !stat.startsWith("Z")
      ? [{ pid: Number(pid), parent: Number(parent), command }]
      : [];
  });
}

function serving(ports: number[]): number[] {
  const table = running();
  const found = new Set(
    table
      .filter(({ command }) => ports.some((port) => command.includes(`--port ${port}`)))
      .map(({ pid }) => pid),
  );
  for (let size = -1; size !== found.size;) {
    size = found.size;
    for (const { pid, parent } of table) if (found.has(parent)) found.add(pid);
  }
  return [...found].sort();
}

const alive = (pids: number[]) =>
  running()
    .filter(({ pid }) => pids.includes(pid))
    .map(({ command }) => command);

async function open(ports: number[]): Promise<number[]> {
  const answers = await Promise.all(
    ports.map(async (port) => {
      const socket = connect(port, "127.0.0.1");
      const connected = await Promise.race([
        once(socket, "connect").then(() => true),
        new Promise<boolean>((settle) => socket.once("error", () => settle(false))),
      ]);
      socket.destroy();
      return connected;
    }),
  );
  return ports.filter((_, index) => answers[index]);
}

const portsOf = ({ api, emulator, origin }: Installation) =>
  [api, emulator, origin].map((url) => Number(new URL(url).port));

function recordedPorts(home: string): number[] {
  const { ports }: { ports: Record<string, number> } = JSON.parse(
    readFileSync(join(home, "installation.json"), "utf8"),
  );
  return Object.values(ports);
}

const storedFiles = ({ dataRoot }: Installation) =>
  ["files", "thumbs", "staging", "backups"].flatMap((name) =>
    readdirSync(join(dataRoot, name), { recursive: true, withFileTypes: true })
      .filter((entry) => entry.isFile() && !entry.name.startsWith("."))
      .map((entry) => join(entry.parentPath, entry.name)),
  );

const digest = (file: string) => createHash("sha256").update(readFileSync(file)).digest("hex");

const detachedWorkers = () => running().filter(({ command }) => command === "sleep 7311");

const test = base.extend<{
  forked: ChildProcess;
  home: string;
  scratch: string;
}>({
  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a fixture's dependencies from this pattern.
  forked: async ({}, provide) => {
    const worker = "subprocess.Popen(['sleep', '7311'], env={}, start_new_session=True)";
    const server = `import subprocess; subprocess.Popen(["${PYTHON}", "-c", "import subprocess; ${worker}"]); __import__("time").sleep(7312)`;
    const parent = spawn(
      PYTHON,
      ["-m", "tests.fork_server", "time:time", "timeit", "-n1", "-r1", server],
      { cwd: BACKEND, stdio: "ignore" },
    );
    try {
      await provide(parent);
    } finally {
      const children = running().filter((found) => found.parent === parent.pid);
      parent.kill("SIGKILL");
      for (const { pid } of [...children, ...detachedWorkers()]) signalTo(pid, "SIGKILL");
    }
  },
  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a fixture's dependencies from this pattern.
  home: async ({}, provide, info) => {
    const home = info.outputPath("installation");
    await clean(home);
    try {
      await provide(home);
    } finally {
      await finish(home, info);
    }
  },
  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a fixture's dependencies from this pattern.
  scratch: async ({}, provide, info) => {
    const scratch = info.outputPath("scratch");
    mkdirSync(scratch, { recursive: true });
    try {
      await provide(scratch);
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  },
});

function strayDotenv(backend: string, outside: string): string {
  const file = join(backend, ".env");
  writeFileSync(file, `VAULT_DB_URL=sqlite:///${outside}\n`, { flag: "wx" });
  return file;
}

const copyBackend = (backend: string) => {
  for (const name of ["alembic", "app", "tests", "uv.lock"])
    cpSync(join(BACKEND, name), join(backend, name), { recursive: true });
};

function duringPortLookup(act: () => void) {
  const original = fs.readFileSync;
  const restore = () => {
    fs.readFileSync = original;
    syncBuiltinESMExports();
  };
  fs.readFileSync = new Proxy(original, {
    apply: (read, _self, args: Parameters<typeof original>) => {
      if (args[0] === "/proc/net/tcp") {
        restore();
        act();
      }
      return read(...args);
    },
  });
  syncBuiltinESMExports();
  return restore;
}

function waitForListener(port: number) {
  const pause = new Int32Array(new SharedArrayBuffer(4));
  const deadline = Date.now() + 30_000;
  while (!execFileSync("ss", ["-ltnH", `sport = :${port}`], { encoding: "utf8" })) {
    if (Date.now() > deadline) throw new Error(`Nothing listens on ${port}`);
    Atomics.wait(pause, 0, 0, 25);
  }
}

function withDatabase<T>(home: string, act: (database: DatabaseSync) => T): T {
  const database = new DatabaseSync(join(home, "data/db/printstash.sqlite"));
  try {
    return act(database);
  } finally {
    database.close();
  }
}

const revision = (home: string) =>
  String(
    withDatabase(home, (database) =>
      database.prepare("SELECT version_num FROM alembic_version").get(),
    )?.version_num,
  );

const stamp = (home: string, version: string) =>
  withDatabase(home, (database) =>
    database.prepare("UPDATE alembic_version SET version_num = ?").run(version),
  );

const DOWNGRADE = `from alembic import command
from app.core.config import settings
from app.db.migrate import _alembic_config
command.downgrade(_alembic_config(settings.db_url), "-1")`;

const downgrade = (home: string) =>
  execFileSync(PYTHON, ["-c", DOWNGRADE], {
    cwd: BACKEND,
    env: { PATH: process.env.PATH, HOME: home, VAULT_DATA_ROOT: join(home, "data") },
    stdio: "pipe",
  });

test.describe("start", () => {
  test("serves the application with its API on the web origin", async ({ home }) => {
    const { origin } = await start(home, { admin: ADMIN });

    expect(await (await fetch(origin)).text()).toContain('<div id="root">');
    expect(await (await fetch(`${origin}/api/v1/setup/status`)).json()).toMatchObject({
      configured: true,
    });
  });

  test("leaves an unconfigured installation when asked for no administrator", async ({ home }) => {
    await start(home, { admin: null });

    expect((await observe(home)).library).toBeNull();
  });

  test("removes the services that did start when another one fails", async ({ home }) => {
    let failure = "";
    await start(home, { env: { VAULT_SETUP_MODE: "nonsense" } }).catch((error: Error) => {
      failure = error.message;
    });

    expect(failure).toContain("backend: gone");
    expect(failure).toContain("setup_mode");
    const ports = [...failure.matchAll(/port (\d+),/g)].map(([, port]) => Number(port));
    expect(ports).toHaveLength(3);
    expect(serving(ports)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("names the port another program took while it was starting", async ({ home }) => {
    const starting = start(home, { admin: ADMIN }).then(
      () => "started",
      (error: Error) => error.message,
    );
    await expect.poll(() => existsSync(join(home, "installation.json"))).toBe(true);
    const [backend] = recordedPorts(home);
    const foreign = createServer((_, response) => response.end("{}"));
    foreign.listen(backend, "127.0.0.1");
    await once(foreign, "listening");
    try {
      const failure = await starting;

      expect(failure).toContain(`backend: port taken, port ${backend}`);
      expect(failure).toContain("Another program listens on the port of: backend");
      expect(existsSync(home)).toBe(false);
    } finally {
      await once(foreign.close(), "close");
    }
  });

  test("lets only one of two simultaneous starts have a directory", async ({ home }) => {
    const results = await Promise.allSettled([
      start(home, { admin: ADMIN }),
      start(home, { admin: ADMIN }),
    ]);

    const refused = results.flatMap((one) => (one.status === "rejected" ? [one.reason] : []));
    expect(refused.map(String)).toEqual([expect.stringContaining("is in use")]);
    expect((await diagnose(home)).failing).toEqual([]);
  });
});

test.describe("two installations", () => {
  test.describe.configure({ mode: "serial" });

  let scratch = "";
  let homes: string[] = [];
  let installations: Installation[];
  let owners: Awaited<ReturnType<typeof session>>[];

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.beforeAll(async ({}, info) => {
    scratch = info.outputPath("scratch");
    homes = [join(scratch, "one"), join(scratch, "two")];
    const vault = join(scratch, "vault");
    installations = [
      await start(homes[0], { admin: ADMIN, vault }),
      await start(homes[1], { admin: ADMIN, vault }),
    ];
    owners = await Promise.all(installations.map((one) => session(one, ADMIN)));
    await owners[0].finished(await owners[0].upload("only-in-one", "orca"));
  });

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.afterAll(async ({}, info) => {
    try {
      await Promise.all(homes.map((home) => finish(home, info)));
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  });

  test("share a vault path without sharing files", async () => {
    const vault = join(scratch, "vault");
    for (const { api } of installations) {
      const { storage } = await (await fetch(`${api}/api/v1/health`)).json();
      expect(storage.diagnostics.roots).toContainEqual(
        expect.objectContaining({ role: "data", path: join(vault, "files") }),
      );
    }
    const [one, two] = await Promise.all(homes.map((home) => observe(home)));
    expect(one.library?.models).toEqual(["only-in-one"]);
    expect(two.library?.models).toEqual([]);
    expect(readdirSync(vault)).toEqual([]);
  });

  test("refuse the edit tag of one another", async () => {
    const [one, two] = owners;
    await two.finished(await two.upload("only-in-two", "orca"));
    const foreign = await one.tag("models/1");
    expect(await one.edit("models/1", foreign)).toBe(200);

    expect(await two.edit("models/1", foreign)).toBe(412);
    expect(await two.edit("models/1", await two.tag("models/1"))).toBe(200);
  });
});

test.describe("reset", () => {
  test.describe.configure({ mode: "serial" });

  let home = "";
  let installation: Installation;
  let pristine: Observation;
  let used: Observation;
  let after: Observation;
  let queued: { job_id: string };
  let usedFiles: string[];
  let usedProcesses: number[];
  let processes: number[];
  let owner: Awaited<ReturnType<typeof session>>;
  let usedTag: string;
  let usedRecord: string;
  let keptRecord: string;

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.beforeAll(async ({}, info) => {
    home = info.outputPath("installation");
    await clean(home);
    installation = await start(home, { admin: ADMIN });
    pristine = await observe(home);
    const traces = await leaveTraces(installation, ADMIN);
    owner = traces.owner;
    used = await observe(home);
    usedFiles = storedFiles(installation);
    usedTag = await owner.tag("models/1");
    mkdirSync(join(home, ".cache"));
    writeFileSync(join(home, ".cache/leftover"), "");
    writeFileSync(join(home, "leftover"), "");
    const record = info.outputPath("previous-record");
    linkSync(join(home, "installation.json"), record);
    usedRecord = readFileSync(record, "utf8");
    queued = await traces.queue();
    usedProcesses = serving(portsOf(installation));
    await reset(home);
    processes = serving(portsOf(installation));
    after = await observe(home);
    keptRecord = readFileSync(record, "utf8");
  });

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.afterAll(({}, info) => finish(home, info));

  test("leaves no user of the previous run", () => {
    expect(used.library?.users).toEqual([ADMIN.username, "leftover"]);
    expect(after.library?.users).toEqual([ADMIN.username]);
  });

  test("leaves no model of the previous run", () => {
    expect(used.library?.models.toSorted()).toEqual(["leftover-part", "leftover-slice"]);
    expect(after.library?.models).toEqual([]);
    expect(after.library?.counts).toEqual(pristine.library?.counts);
  });

  test("leaves no job of the previous run, not even a queued one", async () => {
    const previous = [queued.job_id, ...(used.library?.jobs ?? []).map(({ id }) => id)];
    expect(previous.length).toBeGreaterThanOrEqual(3);
    const left = after.library?.jobs.filter(
      ({ id, kind }) => previous.includes(id) || /^(ingestion|derivatives)\./.test(kind),
    );
    expect(left).toEqual([]);
    expect((await observe(home)).library?.models).toEqual([]);
  });

  test("leaves no stored file of the previous run", () => {
    expect(usedFiles.length).toBeGreaterThanOrEqual(2);
    expect(used.library?.storedBytes).toBeGreaterThan(0);
    expect(storedFiles(installation)).toEqual([]);
    expect(after.library?.storedBytes).toBe(0);
  });

  test("leaves nothing the services wrote to their home directory", () => {
    expect(readdirSync(home).filter((name) => !name.startsWith(".printstash"))).toEqual([
      "backend.log",
      "data",
      "emulator.log",
      "installation.json",
      "tmp",
      "web.log",
    ]);
  });

  test("replaces its record in one step", () => {
    expect(keptRecord).toBe(usedRecord);
    expect(readFileSync(join(home, "installation.json"), "utf8")).not.toBe(usedRecord);
  });

  test("leaves no emulator command of the previous run", () => {
    expect(used.emulator.commands).toContainEqual(expect.stringContaining("/server/files/upload"));
    expect(used.emulator.state).not.toBe("standby");
    expect(after.emulator).toEqual(pristine.emulator);
  });

  test("rejects a session of the previous run", async () => {
    expect(await owner.status("auth/me")).toBe(401);
  });

  test("refuses an edit tag of the previous run", async () => {
    const next = await session(installation, ADMIN);
    await next.finished(await next.upload("leftover-part", "model"));

    expect(await next.edit("models/1", usedTag)).toBe(412);
    expect(await next.edit("models/1", await next.tag("models/1"))).toBe(200);
  });

  test("keeps only the interpreters that never served a request", () => {
    const kept = usedProcesses.filter((pid) => processes.includes(pid));
    expect(usedProcesses.length).toBeGreaterThanOrEqual(5);
    expect(kept).toHaveLength(3);
  });

  test("replaces every process when isolated", async () => {
    await reset(home, { mode: "isolated" });

    const replaced = serving(portsOf(installation));
    expect(replaced.length).toBeGreaterThanOrEqual(5);
    expect(replaced.filter((pid) => processes.includes(pid))).toEqual([]);
  });

  test("recovers an installation whose backend crashed", async () => {
    const [{ pids }] = (await diagnose(home)).services;
    pids.forEach((pid) => process.kill(pid, "SIGKILL"));
    await expect.poll(async () => (await diagnose(home)).failing).toEqual(["backend"]);

    await reset(home);

    expect((await diagnose(home)).failing).toEqual([]);
  });
});

test.describe("an installation that keeps its data", () => {
  test.describe.configure({ mode: "serial" });

  let home = "";
  let ports: number[];
  let owner: Awaited<ReturnType<typeof session>>;
  let used: Observation;

  const kept = async () => {
    const { library } = await observe(home);
    expect(library).toMatchObject({
      users: used.library?.users,
      models: used.library?.models,
      printers: used.library?.printers,
    });
    expect(await owner.status("auth/me")).toBe(200);
  };
  const shutdowns = () =>
    readFileSync(join(home, "backend.log"), "utf8").split("Application shutdown complete").length -
    1;

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.beforeAll(async ({}, info) => {
    home = info.outputPath("installation");
    await clean(home);
    const installation = await start(home, { admin: ADMIN });
    ports = portsOf(installation);
    ({ owner } = await leaveTraces(installation, ADMIN));
    used = await observe(home);
  });

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.afterAll(({}, info) => finish(home, info));

  test("serves it from a new backend after a restart", async () => {
    const [{ pids: before }, ...others] = (await diagnose(home)).services;

    await restart(home);

    const [{ pids: after }, ...same] = (await diagnose(home)).services;
    expect(after.length).toBeGreaterThanOrEqual(2);
    expect(after.filter((pid) => before.includes(pid))).toEqual([]);
    expect(same.map(({ pids }) => pids)).toEqual(others.map(({ pids }) => pids));
    expect(shutdowns()).toBe(1);
    await kept();
  });

  test("is not served when it cannot be migrated", async () => {
    const newest = revision(home);
    await stop(home, ["backend"]);
    stamp(home, "ffffffffffff");
    try {
      await expect(resume(home, ["backend"])).rejects.toThrow(
        /backend: gone[^]*No such revision or branch 'ffffffffffff'/,
      );
      expect(await open(ports.slice(0, 1))).toEqual([]);
    } finally {
      stamp(home, newest);
    }
  });

  test("is migrated before it is served", async () => {
    const newest = revision(home);
    await stop(home, ["backend"]);
    downgrade(home);
    expect(revision(home)).not.toBe(newest);

    await resume(home, ["backend"]);

    expect(revision(home)).toBe(newest);
    await kept();
  });

  test("goes on without the service that was stopped", async () => {
    const [backend, emulator, web] = ports;
    const servers = () =>
      running()
        .filter(({ command }) => [backend, web].some((port) => command.includes(`--port ${port}`)))
        .map(({ pid }) => pid);
    const before = servers();
    expect(before.length).toBeGreaterThanOrEqual(3);

    await stop(home, ["emulator"]);

    expect(await open(ports)).toEqual([backend, web]);
    expect(printerCommands(home)).toEqual(used.emulator.commands);
    await expect(resume(home)).rejects.toThrow("Already running");
    expect(await open([emulator])).toEqual([]);

    await resume(home, ["emulator"]);

    expect(await open(ports)).toEqual(ports);
    expect(servers()).toEqual(before);
  });

  test("serves it at the same addresses after a complete stop", async () => {
    const pids = serving(ports);
    const previous = shutdowns();
    expect(pids.length).toBeGreaterThanOrEqual(5);

    await stop(home);

    expect(alive(pids)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(shutdowns()).toBe(previous + 1);
    await expect(restart(home)).rejects.toThrow("No backend runs");

    await resume(home);

    expect(await open(ports)).toEqual(ports);
    await kept();
  });
});

test.describe("browser session", () => {
  test.use({ serviceWorkers: "block" });

  const workspace = (page: Page) => page.getByRole("button", { name: "My workspace", exact: true });
  const signIn = async (page: Page) => {
    await page.getByLabel("Username").fill(ADMIN.username);
    await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(workspace(page)).toBeVisible();
  };

  test("ends with a reset until the user signs in again", async ({ home, page }) => {
    const { origin } = await start(home, { admin: ADMIN });
    const cookie = async () => {
      const cookies = await page.context().cookies(origin);
      const [{ value }] = cookies.filter(({ name }) => name === "printstash_session");
      return `printstash_session=${value}`;
    };
    const account = async (Cookie: string) =>
      (await fetch(`${origin}/api/v1/auth/me`, { headers: { Cookie } })).status;
    await page.goto(`${origin}/login`);
    await signIn(page);
    await page.reload();
    await expect(workspace(page)).toBeVisible();
    const previous = await cookie();
    expect(await account(previous)).toBe(200);

    await reset(home);

    expect(await account(previous)).toBe(401);
    await page.reload();
    await expect(page).toHaveURL(`${origin}/login`);
    await expect(workspace(page)).toBeHidden();

    await signIn(page);
    await page.reload();
    await expect(workspace(page)).toBeVisible();
    expect(await account(await cookie())).toBe(200);
    expect(await account(previous)).toBe(401);
  });
});

test.describe("an installation in trouble", () => {
  test.describe.configure({ mode: "serial" });

  let dotenv = "";
  let home = "";
  let scratch = "";

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.beforeAll(async ({}, info) => {
    scratch = info.outputPath("scratch");
    home = join(scratch, "installation");
    await start(home, { admin: ADMIN });
  });

  // oxlint-disable-next-line no-empty-pattern -- Playwright reads a hook's dependencies from this pattern.
  test.afterAll(async ({}, info) => {
    if (dotenv) rmSync(dotenv, { force: true });
    try {
      await finish(home, info);
    } finally {
      rmSync(scratch, { recursive: true, force: true });
    }
  });

  test("is not reset while backend/.env could redirect it", { tag: "@alone" }, async () => {
    const outside = join(scratch, "outside.sqlite");
    dotenv = strayDotenv(BACKEND, outside);
    try {
      await expect(reset(home, { mode: "isolated" })).rejects.toThrow("backend/.env");
    } finally {
      rmSync(dotenv);
    }

    expect(existsSync(outside)).toBe(false);
    expect((await diagnose(home)).failing).toEqual([]);
  });

  for (const name of ["data", "tmp", "web.log"])
    test(`is not reset while its ${name} is a link to somewhere else`, async () => {
      const [own, moved, outside] = [join(home, name), join(scratch, "moved"), join(scratch, name)];
      const file = name.endsWith(".log") ? outside : join(outside, "kept.txt");
      mkdirSync(dirname(file), { recursive: true });
      writeFileSync(file, "kept");
      renameSync(own, moved);
      symlinkSync(outside, own);
      try {
        await expect(reset(home)).rejects.toThrow(`so nothing was reset: ${own}`);
      } finally {
        rmSync(own);
        renameSync(moved, own);
      }

      expect(readFileSync(file, "utf8")).toBe("kept");
      expect((await diagnose(home)).failing).toEqual([]);
    });

  test("does not take an installation inside it", async () => {
    await expect(start(join(home, "tmp/inner"), { admin: ADMIN })).rejects.toThrow(
      `inside the installation ${home}`,
    );

    expect(readdirSync(join(home, "tmp"))).not.toContain("inner");
  });

  test("recognises its own server when it starts to listen during the check", async () => {
    const [{ pids, port }] = (await diagnose(home)).services;
    const parents = new Map(running().map(({ pid, parent }) => [pid, parent]));
    const [root] = pids.filter((pid) => !pids.includes(parents.get(pid) ?? 0));
    process.kill(root, "SIGHUP");
    await expect.poll(() => open([port])).toEqual([]);
    const restore = duringPortLookup(() => {
      process.kill(root, "SIGUSR1");
      waitForListener(port);
    });
    try {
      expect((await diagnose(home)).failing).toEqual([]);
      expect(await open([port])).toEqual([port]);
    } finally {
      restore();
    }
  });

  test("is not observed as unconfigured when its backend fails", async () => {
    const [{ pids, port }] = (await diagnose(home)).services;
    pids.forEach((pid) => process.kill(pid, "SIGKILL"));
    await expect.poll(() => open([port])).toEqual([]);
    const failing = createServer((_, response) => response.writeHead(503).end("{}"));
    failing.listen(port, "127.0.0.1");
    await once(failing, "listening");
    try {
      await expect(observe(home)).rejects.toThrow("503");
    } finally {
      await once(failing.close(), "close");
    }
  });

  test("leaves the evidence of a failed test", async () => {
    const attached = new Map<string, string>();
    await finish(home, {
      status: "failed",
      expectedStatus: "passed",
      attach: async (name, { body, path }: { body?: string | Buffer; path?: string } = {}) => {
        attached.set(name, path ? readFileSync(path, "utf8") : String(body));
      },
    });

    expect(attached.get("installation")).toContain("backend: gone");
    expect(attached.get("backend.log")).toContain("Uvicorn running");
    const stored = [...attached.keys()].filter((name) => name.startsWith("data/"));
    expect(stored.filter((name) => name.endsWith(".sqlite"))).toHaveLength(2);
    expect([...attached.keys()].filter((name) => !stored.includes(name)).toSorted()).toEqual([
      "backend.log",
      "emulator.log",
      "installation",
      "web.log",
    ]);
    expect(existsSync(home)).toBe(false);
  });
});

test.describe("diagnose", () => {
  test("names the service that fails", async ({ home }) => {
    await start(home, { admin: ADMIN });
    expect((await diagnose(home)).failing).toEqual([]);

    await test.step("a process that ended", async () => {
      const { services } = await diagnose(home);
      const [, emulator] = services;
      emulator.pids.forEach((pid) => process.kill(pid, "SIGKILL"));
      await expect.poll(async () => alive(emulator.pids)).toEqual([]);

      const cli = spawn(process.execPath, [CLI, "diagnose", home]);
      const [code] = await once(cli, "exit");
      expect(code).toBe(1);
      expect(await diagnose(home)).toMatchObject({
        dataRoot: join(home, "data"),
        failing: ["emulator"],
        services: [
          { service: "backend", state: "ready" },
          { service: "emulator", state: "gone", port: emulator.port, pids: [] },
          { service: "web", state: "ready" },
        ],
      });
    });

    await test.step("a port another program took", async () => {
      const { services } = await diagnose(home);
      const foreign = createServer((_, response) => response.end("{}"));
      foreign.listen(services[1].port, "127.0.0.1");
      await once(foreign, "listening");
      try {
        expect((await diagnose(home)).services[1].state).toBe("port taken");
      } finally {
        await once(foreign.close(), "close");
      }
    });

    await test.step("a process that hangs", async () => {
      const [{ pids }] = (await diagnose(home)).services;
      pids.forEach((pid) => process.kill(pid, "SIGSTOP"));
      expect((await diagnose(home)).services[0].state).toBe("not answering");
    });
  });
});

test.describe("clean", () => {
  test("leaves no process, port or file", async ({ home }) => {
    const installation = await start(home, { admin: ADMIN });
    await leaveTraces(installation, ADMIN);
    const ports = portsOf(installation);
    const pids = serving(ports);
    expect(pids.length).toBeGreaterThanOrEqual(5);

    await clean(home);

    expect(alive(pids)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("recovers from a launcher that was killed while starting", async ({ home }) => {
    const launcher = spawn(process.execPath, [CLI, "start", home], { stdio: "ignore" });
    await expect.poll(() => existsSync(join(home, "emulator.log")), { timeout: 60_000 }).toBe(true);
    const ports = recordedPorts(home);
    await expect.poll(() => serving(ports).length).toBeGreaterThanOrEqual(2);
    launcher.kill("SIGKILL");
    await once(launcher, "exit");
    const pids = serving(ports);
    expect(pids.length).toBeGreaterThanOrEqual(2);

    await clean(home);

    expect(alive(pids)).toEqual([]);
    expect(serving(ports)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("ends the services of a directory that was replaced under them", async ({ home }) => {
    const ports = portsOf(await start(home, { admin: ADMIN }));
    rmSync(home, { recursive: true, force: true, maxRetries: 20, retryDelay: 50 });
    mkdirSync(home);
    writeFileSync(join(home, "written-later"), "");
    try {
      await expect(clean(home)).rejects.toThrow("not an installation");

      expect(serving(ports)).toEqual([]);
      expect(readdirSync(home)).toEqual(["written-later"]);
    } finally {
      rmSync(home, { recursive: true, force: true });
    }
  });

  test("runs by itself when a start is cancelled", async ({ home }) => {
    const launcher = spawn(process.execPath, [CLI, "start", home], { stdio: "ignore" });
    const exit = once(launcher, "exit");
    await expect.poll(() => existsSync(join(home, "emulator.log")), { timeout: 60_000 }).toBe(true);
    const ports = recordedPorts(home);
    launcher.kill("SIGINT");

    expect(await exit).toEqual([1, null]);
    expect(serving(ports)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("ends an installation reached through a link", async ({ home, scratch }) => {
    const [parent, direct] = [join(scratch, "parent"), join(scratch, "direct")];
    symlinkSync(dirname(home), parent);
    symlinkSync(home, direct);
    const ports = portsOf(await start(join(parent, basename(home)), { admin: ADMIN }));
    const pids = serving(ports);
    expect((await diagnose(direct)).failing).toEqual([]);

    await clean(direct);

    expect(alive(pids)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("recovers from a damaged record", async ({ home, scratch }) => {
    const ports = portsOf(await start(home, { admin: ADMIN }));
    const pids = serving(ports);
    writeFileSync(join(home, "installation.json"), "");
    const stopped = join(scratch, "stopped");
    cpSync(home, stopped, { recursive: true });

    await clean(stopped);
    await clean(home);

    expect(existsSync(stopped)).toBe(false);
    expect(alive(pids)).toEqual([]);
    expect(await open(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
  });

  test("refuses the record of another program", async ({ scratch }) => {
    const record = join(scratch, "installation.json");
    writeFileSync(record, JSON.stringify({ ports: { backend: 1, emulator: 2, web: 3 } }));

    await expect(clean(scratch)).rejects.toThrow("not an installation");
    await expect(reset(scratch)).rejects.toThrow("No installation");

    expect(existsSync(record)).toBe(true);
  });

  test("refuses a directory the harness did not create", async ({ scratch }) => {
    const file = join(scratch, "kept.txt");
    writeFileSync(file, "kept");

    await expect(clean(scratch)).rejects.toThrow("not an installation");

    expect(readFileSync(file, "utf8")).toBe("kept");
  });
});

test.describe("database template", () => {
  test("is replaced when a migration adds a head", async ({ scratch }) => {
    const backend = join(scratch, "backend");
    const cache = join(scratch, "cache");
    copyBackend(backend);
    const headOf = (template: string) => {
      const database = new DatabaseSync(join(template, "db/printstash.sqlite"), { readOnly: true });
      try {
        return database.prepare("SELECT version_num FROM alembic_version").all();
      } finally {
        database.close();
      }
    };
    const before = await prepare(databaseTemplate(backend), { cache });
    expect(await prepare(databaseTemplate(backend), { cache })).toBe(before);
    const [{ version_num: head }] = headOf(before);
    writeFileSync(
      join(backend, "alembic/versions/ffffffffffff_harness_probe.py"),
      `revision = "ffffffffffff"\ndown_revision = "${head}"\n\n\ndef upgrade():\n    pass\n`,
    );

    const migrated = await prepare(databaseTemplate(backend), { cache });

    expect(migrated).not.toBe(before);
    expect(headOf(migrated)).toEqual([{ version_num: "ffffffffffff" }]);
  });

  test("is not built while backend/.env could redirect it", async ({ scratch }) => {
    const [backend, cache] = [join(scratch, "backend"), join(scratch, "cache")];
    const outside = join(scratch, "outside.sqlite");
    copyBackend(backend);
    strayDotenv(backend, outside);

    await expect(prepare(databaseTemplate(backend), { cache })).rejects.toThrow("backend/.env");

    expect(existsSync(outside)).toBe(false);
    expect(readdirSync(cache)).toEqual([]);
  });

  test("is not kept when the migration wrote no database", async ({ scratch }) => {
    const [backend, cache] = [join(scratch, "backend"), join(scratch, "cache")];
    mkdirSync(join(backend, "app/db"), { recursive: true });
    writeFileSync(join(backend, "app/db/migrate.py"), "");

    await expect(prepare(databaseTemplate(backend), { cache })).rejects.toThrow("no database");

    expect(readdirSync(cache)).toEqual([]);
  });

  test("is never written by the installations that copy it", async ({ home }) => {
    const template = join(await prepare(databaseTemplate()), "db/printstash.sqlite");
    const content = digest(template);
    const installation = await start(home, { admin: ADMIN });
    const database = join(installation.dataRoot, "db/printstash.sqlite");

    expect(statSync(database).ino).not.toBe(statSync(template).ino);
    expect(digest(database)).not.toBe(content);
    expect(digest(template)).toBe(content);
    expect(statSync(template).mode & 0o222).toBe(0);
  });
});

test.describe("prepared files", () => {
  test("lose what a cancelled build left behind", async ({ scratch }) => {
    const gone = spawn("true");
    await once(gone, "exit");
    const [abandoned, current] = [`building-${gone.pid}-one`, `building-${process.pid}-two`];
    for (const name of [abandoned, current]) mkdirSync(join(scratch, name));
    const recipe = { name: "probe", root: scratch, sources: [], build: async () => {} };

    const ready = await prepare(recipe, { cache: scratch });

    expect(readdirSync(scratch).toSorted()).toEqual([current, basename(ready)].toSorted());
  });
});

test.describe("web bundle", () => {
  test("is built by two starts at once", async ({ scratch }) => {
    const [one, two] = await Promise.all([
      prepare(webBundle, { cache: scratch }),
      prepare(webBundle, { cache: scratch }),
    ]);

    expect(one).toBe(two);
    expect(readdirSync(scratch)).toHaveLength(1);
    expect(existsSync(join(one, "index.html"))).toBe(true);
  });

  test("holds no server address of the shell that built it", async ({ scratch }) => {
    const names = ["VITE_API_URL", "VITE_WS_URL"];
    for (const name of names) process.env[name] = "http://another-server.invalid";
    try {
      const bundle = await prepare(webBundle, { cache: scratch });
      const files = readdirSync(bundle, { recursive: true, withFileTypes: true })
        .filter((entry) => entry.isFile())
        .map((entry) => join(entry.parentPath, entry.name));

      expect(files.length).toBeGreaterThan(10);
      expect(files.filter((file) => readFileSync(file).includes("another-server"))).toEqual([]);
    } finally {
      for (const name of names) delete process.env[name];
    }
  });
});

test.describe("process search", () => {
  test("finds a process while it replaces its program", async ({ scratch }) => {
    const script = '[ $1 -gt 0 ] || exec sleep 60; exec bash -c "$0" "$0" $(($1 - 1))';
    const child = spawn("bash", ["-c", script, script, "2000"], {
      env: {
        PATH: process.env.PATH,
        PRINTSTASH_INSTALLATION: scratch,
        PRINTSTASH_INSTALLATION_SERVICE: "backend",
      },
      stdio: "ignore",
    });
    await once(child, "spawn");
    try {
      const looks = Array.from({ length: 150 }, () => processesOf(scratch).map(({ pid }) => pid));

      expect(looks.filter((found) => !found.includes(child.pid ?? 0))).toEqual([]);
    } finally {
      child.kill("SIGKILL");
    }
  });
});

test.describe("fork server", () => {
  test("ends a worker that detached itself completely", async ({ forked }) => {
    await expect.poll(() => detachedWorkers().map((found) => found.parent)).toEqual([forked.pid]);

    forked.kill("SIGHUP");

    await expect.poll(detachedWorkers).toEqual([]);
    expect(forked.exitCode).toBeNull();
  });

  test("keeps the data across a restart the administrator requests", async ({ home }) => {
    const installation = await start(home, { admin: ADMIN });
    const owner = await session(installation, ADMIN);
    await owner.finished(await owner.upload("kept-slice", "orca"));
    const { pids } = (await diagnose(home)).services[0];

    await owner.send("system/restart", {});

    await expect
      .poll(
        async () => {
          const [backend] = (await diagnose(home)).services;
          return (
            backend.state === "ready" && backend.pids.filter((pid) => pids.includes(pid)).length
          );
        },
        { timeout: 30_000 },
      )
      .toBe(1);
    expect((await observe(home)).library?.models).toEqual(["kept-slice"]);
  });
});
