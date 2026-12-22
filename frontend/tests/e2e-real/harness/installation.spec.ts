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
import {
  cpSync,
  existsSync,
  mkdirSync,
  readFileSync,
  readdirSync,
  rmSync,
  statSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:http";
import { connect } from "node:net";
import { join } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { expect, test as base, type Page } from "@playwright/test";
import {
  clean,
  diagnose,
  observe,
  reset,
  start,
  type Installation,
  type Observation,
} from "./installation.ts";
import { signalTo } from "./processes.ts";
import { leaveTraces, session } from "./journey.ts";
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
  pair: [string, string];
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
      await clean(home);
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
  pair: async ({ scratch }, provide) => {
    const pair: [string, string] = [join(scratch, "one"), join(scratch, "two")];
    try {
      await provide(pair);
    } finally {
      await Promise.all(pair.map(clean));
    }
  },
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

  test("lets two installations share a vault path without sharing files", async ({
    pair: [one, two],
    scratch,
  }) => {
    const vault = join(scratch, "vault");
    const first = await start(one, { admin: ADMIN, vault });
    const second = await start(two, { admin: ADMIN, vault });
    const owner = await session(first, ADMIN);
    await owner.finished(await owner.upload("only-in-one", "orca"));

    for (const { api } of [first, second]) {
      const { storage } = await (await fetch(`${api}/api/v1/health`)).json();
      expect(storage.diagnostics.roots).toContainEqual(
        expect.objectContaining({ role: "data", path: join(vault, "files") }),
      );
    }
    expect((await observe(one)).library?.models).toEqual(["only-in-one"]);
    expect((await observe(two)).library?.models).toEqual([]);
    expect(readdirSync(vault)).toEqual([]);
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
    queued = await traces.queue();
    usedProcesses = serving(portsOf(installation));
    await reset(home);
    processes = serving(portsOf(installation));
    after = await observe(home);
  });

  test.afterAll(() => clean(home));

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

  test("leaves no emulator command of the previous run", () => {
    expect(used.emulator.commands).toContainEqual(expect.stringContaining("/server/files/upload"));
    expect(used.emulator.state).not.toBe("standby");
    expect(after.emulator).toEqual(pristine.emulator);
  });

  test("rejects a session of the previous run", async () => {
    expect(await owner.status("auth/me")).toBe(401);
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

test.describe("browser session", () => {
  test.use({ serviceWorkers: "block" });

  const upload = (page: Page) => page.getByRole("button", { name: "Upload", exact: true });
  const signIn = async (page: Page) => {
    await page.getByLabel("Username").fill(ADMIN.username);
    await page.getByLabel("Password", { exact: true }).fill(ADMIN.password);
    await page.getByRole("button", { name: "Sign in", exact: true }).click();
    await expect(upload(page)).toBeVisible();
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
    await expect(upload(page)).toBeVisible();
    const previous = await cookie();
    expect(await account(previous)).toBe(200);

    await reset(home);

    expect(await account(previous)).toBe(401);
    await page.reload();
    await expect(page).toHaveURL(`${origin}/login`);
    await expect(upload(page)).toBeHidden();

    await signIn(page);
    await page.reload();
    await expect(upload(page)).toBeVisible();
    expect(await account(await cookie())).toBe(200);
    expect(await account(previous)).toBe(401);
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

  test("ends the services of a directory that was deleted under them", async ({ home }) => {
    const ports = portsOf(await start(home, { admin: ADMIN }));
    execFileSync("rm", ["-rf", home]);
    mkdirSync(home);
    writeFileSync(join(home, "written-later"), "");

    await clean(home);

    expect(serving(ports)).toEqual([]);
    expect(existsSync(home)).toBe(false);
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
    for (const name of ["alembic", "app", "tests", "uv.lock"])
      cpSync(join(BACKEND, name), join(backend, name), { recursive: true });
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
