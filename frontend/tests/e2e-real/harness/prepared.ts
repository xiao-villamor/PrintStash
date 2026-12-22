import { execFile } from "node:child_process";
import { createHash } from "node:crypto";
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
import { promisify } from "node:util";

const run = promisify(execFile);

export const FRONTEND = resolve(import.meta.dirname, "../../..");
export const BACKEND = resolve(FRONTEND, "../backend");
export const PYTHON = join(BACKEND, ".venv/bin/python");
/** Outside `.data`, which the shared real suite deletes on every launch. */
export const CACHE = resolve(import.meta.dirname, "../.harness");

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
  const building = mkdtempSync(join(cache, "building-"));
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

/** Copy a prepared result into a directory whose owner may then write to it. */
export function copyPrepared(ready: string, directory: string) {
  cpSync(ready, directory, { recursive: true });
  writable(directory, 0o600);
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
      await run(PYTHON, ["-m", "app.db.migrate"], {
        cwd: backend,
        env: {
          PATH: process.env.PATH,
          HOME: directory,
          LANG: "C.UTF-8",
          VAULT_DATA_ROOT: directory,
        },
        signal,
      });
    },
  };
}

/**
 * The production bundle. It holds no API address, so every installation can serve it.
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
    const { VITE_API_URL: _address, ...env } = process.env;
    const target = ["--outDir", directory, "--emptyOutDir", "--logLevel", "error", "--bypass-lock"];
    await run("node_modules/.bin/vite", ["build", ...target], { cwd: FRONTEND, env, signal });
  },
};
