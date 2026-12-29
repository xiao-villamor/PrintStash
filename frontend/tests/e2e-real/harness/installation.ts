import { spawn } from "node:child_process";
import { once } from "node:events";
import {
  closeSync,
  existsSync,
  lstatSync,
  mkdirSync,
  openSync,
  readFileSync,
  readdirSync,
  readlinkSync,
  renameSync,
  rmSync,
  truncateSync,
  writeFileSync,
} from "node:fs";
import { createServer } from "node:net";
import { basename, dirname, join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { request } from "@playwright/test";
import { ADMIN, createFirstAdmin } from "../helpers.ts";
import {
  BACKEND,
  FRONTEND,
  PYTHON,
  databaseTemplate,
  installDatabase,
  prepare,
  refuseDotenv,
  webBundle,
} from "./prepared.ts";
import {
  HOME_VARIABLE,
  SERVICE_VARIABLE,
  holds,
  killAll,
  listener,
  processesOf,
  signalTo,
  untilGone,
} from "./processes.ts";

const SERVICES = ["backend", "emulator", "web"] as const;
export type Service = (typeof SERVICES)[number];
type Services = readonly Service[];
export type Admin = { username: string; password: string };

/** How long the services may take to answer, whatever test is waiting for them. */
export const LAUNCH_TIMEOUT_MS = 120_000;
const PROBE_TIMEOUT_MS = 5_000;
const LOG_TAIL = 4_000;
const PAGE = 200;

/**
 * What a journey may choose about its installation, and what every reset restores.
 *
 * `admin` is the first administrator, or null to leave the installation unconfigured.
 * `env` adds to the backend's environment. `printer` adds arguments of the printer
 * emulator, which win over the harness's own. `vault` is the absolute path at which the
 * backend sees its data. It then runs in a private mount namespace, so two
 * installations can share the path and no files.
 */
export type Options = {
  admin: Admin | null;
  env: Record<string, string>;
  printer: string[];
  vault: string | null;
};

type Stored = Options & {
  ports: Record<Service, number>;
  prepared: { database: string; web: string };
  token: string | null;
};

export type Installation = {
  home: string;
  dataRoot: string;
  api: string;
  origin: string;
  emulator: string;
  admin: Admin | null;
};

const OWNER = "PrintStash installation harness\n";
const ownerFile = (home: string) => join(home, ".printstash-harness");
const recordFile = (home: string) => join(home, "installation.json");
const logFile = (home: string, service: Service) => join(home, `${service}.log`);
const dataRoot = (home: string) => join(home, "data");
const temporary = (home: string) => join(home, "tmp");
const address = (port: number) => `http://127.0.0.1:${port}`;

function placeOf(place: string): string {
  const path = resolve(place);
  if (path === dirname(path)) return path;
  const real = join(placeOf(dirname(path)), basename(path));
  if (!lstatSync(real, { throwIfNoEntry: false })?.isSymbolicLink()) return real;
  return placeOf(resolve(dirname(real), readlinkSync(real)));
}

function writeWhole(file: string, content: string) {
  writeFileSync(`${file}.new`, content, { mode: 0o600 });
  renameSync(`${file}.new`, file);
}

function save(home: string, record: Stored) {
  writeWhole(recordFile(home), JSON.stringify(record, null, 2));
}

function owned(home: string): boolean {
  return existsSync(ownerFile(home)) && readFileSync(ownerFile(home), "utf8") === OWNER;
}

function recorded(home: string): Stored | null {
  if (!existsSync(recordFile(home))) return null;
  try {
    const record = JSON.parse(readFileSync(recordFile(home), "utf8"));
    return SERVICES.every((service) => Number.isInteger(record?.ports?.[service])) ? record : null;
  } catch (error) {
    if (error instanceof SyntaxError) return null;
    throw error;
  }
}

function load(home: string): Stored {
  if (!owned(home)) throw new Error(`No installation at ${home}`);
  const record = recorded(home);
  if (!record) throw new Error(`The record of ${home} is damaged. Clean it and start again.`);
  return record;
}

function describe(home: string, { ports, admin }: Stored): Installation {
  return {
    home,
    dataRoot: dataRoot(home),
    api: address(ports.backend),
    origin: address(ports.web),
    emulator: address(ports.emulator),
    admin,
  };
}

/** The addresses and administrator of an installation that `start` made. */
export function locate(place: string): Installation {
  const home = placeOf(place);
  return describe(home, load(home));
}

async function freePorts(): Promise<Record<Service, number>> {
  const reserve = async () => {
    const server = createServer().listen(0, "127.0.0.1");
    await once(server, "listening");
    const bound = server.address();
    // oxlint-disable-next-line anti-slop/no-runtime-typeof -- Node returns a string for named pipes. Only TCP addresses have a port.
    if (!bound || typeof bound === "string") throw new Error("Missing TCP port");
    return { server, port: bound.port };
  };
  const reserved = await Promise.all(SERVICES.map(reserve));
  await Promise.all(reserved.map(({ server }) => once(server.close(), "close")));
  const [backend, emulator, web] = reserved.map(({ port }) => port);
  return { backend, emulator, web };
}

type Launch = { migrates?: boolean };

function commandOf(
  home: string,
  service: Service,
  record: Stored,
  { migrates = false }: Launch,
): [string, ...string[]] {
  const { ports, prepared, printer, vault } = record;
  const port = ["--port", String(ports[service])];
  const forked: [string, ...string[]] = [PYTHON, "-m", "tests.fork_server"];
  if (service === "web")
    return [
      join(FRONTEND, "node_modules/.bin/vite"),
      "preview",
      "--outDir",
      prepared.web,
      "--host=127.0.0.1",
      "--strictPort",
      "--bypass-lock",
      ...port,
    ];
  if (service === "emulator")
    return [
      ...forked,
      "printstash_core_testkit.mock_printer:create_app",
      "tests.fakes.mock_printer",
      "--log-requests",
      "--print-seconds=3",
      ...printer,
      ...port,
    ];
  const server: [string, ...string[]] = [
    ...forked,
    "app.main:app.openapi",
    "uvicorn",
    "app.main:app",
    "--host=127.0.0.1",
    "--timeout-keep-alive=120",
    ...port,
  ];
  if (!vault && !migrates) return server;
  const steps = [
    ...(vault ? ['mount --bind "$1" "$2"'] : []),
    ...(migrates ? ['"$3" -m app.db.migrate'] : []),
    'shift 2; exec "$@"',
  ];
  const shell: [string, ...string[]] = ["bash", "-ec", steps.join("; "), "backend"];
  shell.push(dataRoot(home), vault ?? "", ...server);
  return vault ? ["unshare", "-Urm", ...shell] : shell;
}

function environmentOf(home: string, service: Service, record: Stored) {
  const shared = {
    PATH: process.env.PATH ?? "",
    LANG: "C.UTF-8",
    TZ: "UTC",
    HOME: home,
    TMPDIR: temporary(home),
    OPENBLAS_NUM_THREADS: "1",
    [HOME_VARIABLE]: home,
    [SERVICE_VARIABLE]: service,
  };
  if (service === "emulator") return shared;
  if (service === "web") return { ...shared, VITE_API_URL: address(record.ports.backend) };
  return {
    ...shared,
    VAULT_DATA_ROOT: record.vault ?? dataRoot(home),
    VAULT_SETUP_MODE: "trusted_network",
    VAULT_PRINTER_DISCOVERY_NETWORK: "off",
    VAULT_RESTART_ENABLED: "true",
    VAULT_BGCODE_EXECUTABLE: process.env.VAULT_BGCODE_EXECUTABLE ?? "bgcode",
    ...record.env,
  };
}

async function launch(home: string, service: Service, record: Stored, options: Launch = {}) {
  const [command, ...args] = commandOf(home, service, record, options);
  const output = openSync(logFile(home, service), "a");
  try {
    const child = spawn(command, args, {
      cwd: service === "web" ? FRONTEND : BACKEND,
      detached: true,
      env: environmentOf(home, service, record),
      stdio: ["ignore", output, output],
    });
    await once(child, "spawn");
    child.unref();
  } finally {
    closeSync(output);
  }
}

const runs = (home: string, service: Service) =>
  processesOf(home).some((found) => found.service === service);

export type ServiceState = "ready" | "gone" | "not listening" | "port taken" | "not answering";

async function answers(service: Service, port: number): Promise<boolean> {
  const path = { backend: "/api/v1/health", emulator: "/printer/info", web: "/" }[service];
  try {
    const response = await fetch(address(port) + path, {
      signal: AbortSignal.timeout(PROBE_TIMEOUT_MS),
    });
    if (!response.ok) return false;
    if (service !== "backend") return true;
    const health = await response.json();
    return health.status === "ok" && health.storage.provider === "local";
  } catch {
    return false;
  }
}

async function stateOf(home: string, service: Service, port: number): Promise<ServiceState> {
  const socket = listener(port);
  const own = processesOf(home).filter((found) => found.service === service);
  if (socket && !own.some((found) => holds(found, socket))) return "port taken";
  if (!own.length) return "gone";
  if (!socket) return "not listening";
  return (await answers(service, port)) ? "ready" : "not answering";
}

export type Diagnosis = {
  home: string;
  dataRoot: string;
  failing: Service[];
  services: {
    service: Service;
    state: ServiceState;
    pids: number[];
    port: number;
    log: string;
    tail: string;
  }[];
};

/** Which service fails and why: its state, processes, port and the end of its log. */
export async function diagnose(place: string): Promise<Diagnosis> {
  const home = placeOf(place);
  const { ports } = load(home);
  const processes = processesOf(home);
  const services = await Promise.all(
    SERVICES.map(async (service) => {
      const log = logFile(home, service);
      return {
        service,
        state: await stateOf(home, service, ports[service]),
        pids: processes.filter((found) => found.service === service).map(({ pid }) => pid),
        port: ports[service],
        log,
        tail: existsSync(log) ? readFileSync(log, "utf8").slice(-LOG_TAIL) : "",
      };
    }),
  );
  const failing = services.filter(({ state }) => state !== "ready").map(({ service }) => service);
  return { home, dataRoot: dataRoot(home), failing, services };
}

export function report({ home, dataRoot: data, services }: Diagnosis): string {
  const lines = services.map(({ service, state, pids, port, log, tail }) => {
    const line = `${service}: ${state}, port ${port}, pids ${pids.join(" ") || "none"}, log ${log}`;
    return state === "ready" ? line : `${line}\n${tail}`;
  });
  return [`installation ${home}, data ${data}`, ...lines].join("\n");
}

async function untilReady(
  home: string,
  { ports }: Stored,
  { services = SERVICES, signal }: { services?: Services; signal?: AbortSignal } = {},
) {
  const deadline = Date.now() + LAUNCH_TIMEOUT_MS;
  for (;;) {
    signal?.throwIfAborted();
    const states = await Promise.all(
      services.map((service) => stateOf(home, service, ports[service])),
    );
    if (states.every((state) => state === "ready")) return;
    const lost = states.some((state) => state === "gone" || state === "port taken");
    if (lost || Date.now() > deadline)
      throw new Error(`The installation did not start.\n${report(await diagnose(home))}`);
    await delay(25);
  }
}

async function signIn(api: string, admin: Admin): Promise<string> {
  const login = await fetch(`${api}/api/v1/auth/login`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(admin),
  });
  if (!login.ok) throw new Error(`Sign-in as ${admin.username} failed: ${login.status}`);
  return (await login.json()).access_token;
}

async function isSignedIn(api: string, token: string): Promise<boolean> {
  const headers = { Authorization: `Bearer ${token}` };
  return (await fetch(`${api}/api/v1/auth/me`, { headers })).status !== 401;
}

async function preparedNow(signal?: AbortSignal): Promise<Stored["prepared"]> {
  refuseDotenv();
  const [database, web] = await Promise.all([
    prepare(databaseTemplate(), { signal }),
    prepare(webBundle, { signal }),
  ]);
  return { database, web };
}

async function bringUp(home: string, record: Stored, signal?: AbortSignal): Promise<Installation> {
  refuseDotenv();
  installDatabase(record.prepared.database, dataRoot(home));
  const roots = processesOf(home).filter(({ root }) => root);
  await Promise.all(
    SERVICES.map(async (service) => {
      const running = roots.find((found) => found.service === service);
      if (!running) await launch(home, service, record);
      else if (service !== "web") signalTo(running.pid, "SIGUSR1");
    }),
  );
  await untilReady(home, record, { signal });
  const installation = describe(home, record);
  const { api, admin } = installation;
  if (admin) {
    const context = await request.newContext();
    try {
      await createFirstAdmin(context, api, admin);
    } finally {
      await context.dispose();
    }
  }
  save(home, { ...record, token: admin && (await signIn(api, admin)) });
  return installation;
}

function requireUnused(home: string) {
  if (processesOf(home).length || (existsSync(home) && readdirSync(home).length))
    throw new Error(`${home} is in use. Clean it first.`);
  for (let outer = dirname(home); outer !== dirname(outer); outer = dirname(outer))
    if (owned(outer))
      throw new Error(`${home} is inside the installation ${outer}, which would delete it.`);
}

function claim(home: string) {
  mkdirSync(home, { recursive: true });
  try {
    writeFileSync(ownerFile(home), OWNER, { flag: "wx", mode: 0o600 });
  } catch (error) {
    if (!(error instanceof Error && "code" in error && error.code === "EEXIST")) throw error;
    throw new Error(`${home} is in use. Clean it first.`, { cause: error });
  }
}

/** Start an installation in `home`, a new or empty directory that it then owns. */
export async function start(
  place: string,
  options: Partial<Options> & { signal?: AbortSignal } = {},
): Promise<Installation> {
  const { signal, admin = ADMIN, env = {}, printer = [], vault = null } = options;
  const home = placeOf(place);
  if (!existsSync(PYTHON)) throw new Error("Run `uv sync --locked --extra dev` in backend/ first.");
  requireUnused(home);
  const prepared = await preparedNow(signal);
  const record = { admin, env, printer, vault, ports: await freePorts(), prepared, token: null };
  requireUnused(home);
  claim(home);
  try {
    save(home, record);
    for (const directory of [dataRoot(home), temporary(home)]) mkdirSync(directory);
    if (vault) mkdirSync(vault, { recursive: true });
    return await bringUp(home, record, signal);
  } catch (error) {
    const failed = await clean(home).then(
      () => null,
      (reason: Error) => reason.message,
    );
    if (!failed) throw error;
    const reason = error instanceof Error ? error.message : String(error);
    throw new Error(`${reason}\nCleaning up also failed: ${failed}`, { cause: error });
  }
}

function requireOwnEntries(directories: string[], logs: string[]) {
  const kind = (path: string) => lstatSync(path, { throwIfNoEntry: false });
  const foreign = [
    ...directories.filter((path) => !kind(path)?.isDirectory()),
    ...logs.filter((path) => kind(path)?.isFile() === false),
  ];
  if (foreign.length)
    throw new Error(`Not made by the harness, so nothing was reset: ${foreign.join(", ")}`);
}

function empty(directory: string, kept: string[] = []) {
  for (const name of readdirSync(directory)) {
    const entry = join(directory, name);
    if (!kept.includes(entry)) rmSync(entry, { recursive: true, force: true });
  }
}

export type ResetMode = "fork" | "isolated";

/**
 * Return to the state `start` left, on the same addresses.
 *
 * `fork` ends the servers and forks new ones from interpreters that only imported the
 * code. `isolated` replaces every process, to confirm a failure. Changed sources
 * always do, because a fork would still run the old code.
 */
export async function reset(
  place: string,
  { mode = "fork", signal }: { mode?: ResetMode; signal?: AbortSignal } = {},
): Promise<Installation> {
  const home = placeOf(place);
  const record = load(home);
  const directories = [dataRoot(home), temporary(home)];
  const logs = SERVICES.map((service) => logFile(home, service));
  requireOwnEntries(directories, logs);
  const prepared = await preparedNow(signal);
  const same =
    prepared.database === record.prepared.database && prepared.web === record.prepared.web;
  if (mode === "fork" && same) {
    const kept = ({ root, service }: { root: boolean; service: string }) =>
      root || service === "web";
    for (const found of processesOf(home))
      if (found.root && found.service !== "web") signalTo(found.pid, "SIGHUP");
    await untilGone(home, { kept });
  } else await killAll(home);
  empty(home, [ownerFile(home), recordFile(home), ...directories, ...logs]);
  for (const directory of directories) empty(directory);
  for (const log of logs) if (existsSync(log)) truncateSync(log);
  return bringUp(home, { ...record, prepared, token: null }, signal);
}

/**
 * Stop some services, or all of them, and keep everything they stored.
 *
 * Each process is asked once to end in order. One that has not ended when `untilGone`
 * gives up is an error, and goes on running.
 */
export async function stop(place: string, services: Services = SERVICES): Promise<void> {
  const home = placeOf(place);
  load(home);
  const asked = new Set<number>();
  await untilGone(home, {
    kept: ({ service }) => !services.some((stopped) => stopped === service),
    step: ({ pid }) => {
      if (!asked.has(pid)) signalTo(pid, "SIGTERM");
      asked.add(pid);
    },
  });
}

/**
 * Start again, over the stored data and on the same addresses, services that `stop` ended.
 *
 * The backend first migrates that data, as every start of the container does. It is not
 * served when the migration fails, and the error carries the end of the migration's log.
 */
export async function resume(place: string, services: Services = SERVICES): Promise<void> {
  const home = placeOf(place);
  const record = load(home);
  refuseDotenv();
  const already = services.filter((service) => runs(home, service));
  if (already.length) throw new Error(`Already running in ${home}: ${already.join(", ")}`);
  await Promise.all(services.map((service) => launch(home, service, record, { migrates: true })));
  await untilReady(home, record, { services });
}

/** Restart the backend as a restarted container does: a new process, after a migration. */
export async function restart(place: string): Promise<void> {
  const home = placeOf(place);
  if (!runs(home, "backend")) throw new Error(`No backend runs in ${home}`);
  await stop(home, ["backend"]);
  await resume(home, ["backend"]);
}

type Named = { id: number; name: string };

/** What an administrator can read of the vault. */
export type Library = {
  users: string[];
  models: string[];
  trashed: string[];
  printers: string[];
  jobs: { id: string; kind: string; state: string }[];
  counts: { models: number; files: number; printers: number; print_jobs: number };
  storedBytes: number;
};

export type Observation = {
  library: Library | null;
  emulator: {
    commands: string[];
    files: string[];
    state: string;
  };
};

async function observeLibrary(api: string, token: string): Promise<Library> {
  const read = async <T>(path: string): Promise<T> => {
    const response = await fetch(`${api}/api/v1/${path}`, {
      headers: { Authorization: `Bearer ${token}` },
    });
    if (!response.ok) throw new Error(`Reading ${path} failed: ${response.status}`);
    return response.json();
  };
  const all = async (path: string) => {
    const names: string[] = [];
    for (;;) {
      const page = await read<Named[]>(`${path}?limit=${PAGE}&offset=${names.length}`);
      names.push(...page.map(({ name }) => name));
      if (page.length < PAGE) return names;
    }
  };
  const [users, models, trashed, printers, jobs, health, storage] = await Promise.all([
    read<{ username: string }[]>("admin/users"),
    all("models"),
    all("models/trash"),
    read<Named[]>("printers"),
    read<{ job_id: string; kind: string; state: string }[]>(
      "jobs?include_system=true&terminal_limit=100",
    ),
    read<{ metrics: Library["counts"] }>("health/details"),
    read<{ inventory: { logical_bytes: number } }>("storage/inventory"),
  ]);
  return {
    users: users.map(({ username }) => username),
    models,
    trashed,
    printers: printers.map(({ name }) => name),
    jobs: jobs.map(({ job_id: id, kind, state }) => ({ id, kind, state })),
    counts: health.metrics,
    storedBytes: storage.inventory.logical_bytes,
  };
}

/** The requests that can change the printer, in arrival order, even while it is stopped. */
export function printerCommands(place: string): string[] {
  const requests = readFileSync(logFile(placeOf(place), "emulator"), "utf8").matchAll(
    /"((?!GET|HEAD|OPTIONS|WebSocket)[A-Z]+ \S+) HTTP/g,
  );
  return [...requests].map(([, line]) => line);
}

/**
 * Read the current state through the public API and the emulator.
 *
 * `library` is null while nobody has configured the installation. `commands` are
 * those of `printerCommands`.
 * It signs in as the installation's first administrator. Pass `admin` when the
 * journey configured the installation itself or changed that password.
 */
export async function observe(
  place: string,
  options: { admin?: Admin } = {},
): Promise<Observation> {
  const home = placeOf(place);
  const record = load(home);
  const { api, emulator } = describe(home, record);
  const setup = await fetch(`${api}/api/v1/setup/status`);
  if (!setup.ok) throw new Error(`Reading setup/status failed: ${setup.status}`);
  const status = await setup.json();
  let library: Library | null = null;
  if (status.configured) {
    const admin = options.admin ?? record.admin;
    if (!admin) throw new Error("A journey configured this installation. Pass its administrator.");
    const kept = options.admin ? null : record.token;
    const token = kept && (await isSignedIn(api, kept)) ? kept : await signIn(api, admin);
    library = await observeLibrary(api, token);
  }
  const [files, printer] = await Promise.all(
    ["/server/files/list", "/printer/objects/query?print_stats"].map(async (path) => {
      const response = await fetch(emulator + path);
      if (!response.ok) throw new Error(`Reading the emulator failed: ${response.status}`);
      return (await response.json()).result;
    }),
  );
  return {
    library,
    emulator: {
      commands: printerCommands(home),
      files: files.map(({ path }: { path: string }) => path),
      state: printer.status.print_stats.state,
    },
  };
}

/**
 * End every process of the installation and remove its directory.
 *
 * It needs no living owner, so it also recovers from a crash, a cancelled start or a
 * damaged record, and repeating it is harmless. A directory without the harness's mark
 * keeps its content. Services that run from it are still ended.
 */
export async function clean(place: string): Promise<void> {
  const home = placeOf(place);
  const record = recorded(home);
  await killAll(home);
  if (existsSync(home) && readdirSync(home).length && !owned(home))
    throw new Error(`${home} is not an installation, so nothing was removed.`);
  const held = record ? SERVICES.filter((service) => listener(record.ports[service])) : [];
  rmSync(home, { recursive: true, force: true });
  if (held.length) throw new Error(`Another program listens on the port of: ${held.join(", ")}`);
}
