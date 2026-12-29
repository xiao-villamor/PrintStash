import { execFile } from "node:child_process";
import { createHash, randomBytes } from "node:crypto";
import {
  chmodSync,
  cpSync,
  existsSync,
  mkdirSync,
  mkdtempSync,
  readFileSync,
  readdirSync,
  renameSync,
  rmSync,
  statSync,
} from "node:fs";
import { join, relative, resolve } from "node:path";
import { DatabaseSync } from "node:sqlite";
import { promisify } from "node:util";

const run = promisify(execFile);

export const FRONTEND = resolve(import.meta.dirname, "../../..");
export const BACKEND = resolve(FRONTEND, "../backend");
export const PYTHON = join(BACKEND, ".venv/bin/python");
/** Outside `.data`, which the shared real suite deletes on every launch. */
export const CACHE = resolve(import.meta.dirname, "../.harness");

const DATABASE = "db/printstash.sqlite";
const DERIVED = new Set(["node_modules", "__pycache__", "dist", "__tests__", "routeTree.gen.ts"]);

function filesIn(path: string): string[] {
  if (!existsSync(path)) return [];
  if (!statSync(path).isDirectory()) return [path];
  return readdirSync(path)
    .filter((name) => !DERIVED.has(name))
    .sort()
    .flatMap((name) => filesIn(join(path, name)));
}

function writable(directory: string, mode: number) {
  for (const entry of readdirSync(directory, { recursive: true, withFileTypes: true }))
    if (entry.isFile()) chmodSync(join(entry.parentPath, entry.name), mode);
}

/** Something slow to build that depends only on the content of its sources. */
export type Recipe = {
  name: string;
  root: string;
  sources: string[];
  build: (directory: string, signal?: AbortSignal) => Promise<void>;
};

export function keyOf({ name, root, sources }: Recipe): string {
  const hash = createHash("sha256");
  for (const file of sources.flatMap((source) => filesIn(join(root, source)))) {
    hash.update(`${relative(root, file)}\0`);
    hash.update(createHash("sha256").update(readFileSync(file)).digest());
  }
  return `${name}-${hash.digest("hex").slice(0, 24)}`;
}

/**
 * Build a recipe once per content of its sources and return the read-only result.
 * It appears under its key only when complete, so an interrupted build is never used.
 */
export async function prepare(
  recipe: Recipe,
  { cache = CACHE, signal }: { cache?: string; signal?: AbortSignal } = {},
): Promise<string> {
  const ready = join(cache, keyOf(recipe));
  if (existsSync(ready)) return ready;
  mkdirSync(cache, { recursive: true });
  for (const name of readdirSync(cache)) {
    const [, builder] = /^building-(\d+)-/.exec(name) ?? [];
    if (builder && !existsSync(`/proc/${builder}`))
      rmSync(join(cache, name), { recursive: true, force: true });
  }
  const building = mkdtempSync(join(cache, `building-${process.pid}-`));
  try {
    await recipe.build(building, signal);
    writable(building, 0o444);
    if (!existsSync(ready)) renameSync(building, ready);
  } catch (error) {
    if (!existsSync(ready)) throw error;
  } finally {
    rmSync(building, { recursive: true, force: true });
  }
  return ready;
}

/**
 * Copy a prepared data root into a directory whose owner may then write to it.
 *
 * The migration names each database it creates, and edit tags carry that name. A copy
 * needs its own, or one installation would accept the tags of another.
 */
export function installDatabase(ready: string, directory: string) {
  cpSync(ready, directory, { recursive: true });
  writable(directory, 0o600);
  const database = new DatabaseSync(join(directory, DATABASE));
  try {
    const { changes } = database
      .prepare("UPDATE library_revision SET epoch = ?")
      .run(randomBytes(16).toString("hex"));
    if (changes !== 1) throw new Error(`Expected one database identity, found ${changes}`);
  } finally {
    database.close();
  }
}

/**
 * The backend reads `.env` from its own directory, whatever environment it receives.
 * One that names a database would send migrations and writes outside the installation.
 */
export function refuseDotenv(backend = BACKEND) {
  if (existsSync(join(backend, ".env")))
    throw new Error("backend/.env could point an installation at real data. Remove it first.");
}

/** A data root the backend's own first boot step migrated to the newest schema. */
export function databaseTemplate(backend = BACKEND): Recipe {
  return {
    name: "database",
    root: backend,
    sources: [
      "alembic",
      "app",
      "packages/printstash-core/src",
      "tests/fakes/mock_printer.py",
      "tests/fork_server.py",
      "uv.lock",
    ],
    build: async (directory, signal) => {
      refuseDotenv(backend);
      await run(PYTHON, ["-m", "app.db.migrate"], {
        cwd: backend,
        env: {
          PATH: process.env.PATH,
          HOME: directory,
          LANG: "C.UTF-8",
          VAULT_DATA_ROOT: directory,
          VAULT_PRINTER_DISCOVERY_NETWORK: "off",
        },
        signal,
      });
      if (!existsSync(join(directory, DATABASE)))
        throw new Error("The migration left no database in its data root.");
    },
  };
}

/**
 * The production bundle. It holds no server address, so every installation can serve it.
 * An empty variable also overrides the one an environment file of the project sets.
 * Vite refuses a second build of a project, but each of these has its own directory.
 */
export const webBundle: Recipe = {
  name: "web",
  root: FRONTEND,
  sources: [
    ".env",
    ".env.local",
    ".env.production",
    ".env.production.local",
    "index.html",
    "package.json",
    "packages",
    "pnpm-lock.yaml",
    "public",
    "scripts",
    "src",
    "tsconfig.json",
    "vite.config.ts",
  ],
  build: async (directory, signal) => {
    const env = { ...process.env, VITE_API_URL: "", VITE_WS_URL: "" };
    const target = ["--outDir", directory, "--emptyOutDir", "--logLevel", "error", "--bypass-lock"];
    await run("node_modules/.bin/vite", ["build", ...target], { cwd: FRONTEND, env, signal });
  },
};
