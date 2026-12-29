/**
 * Break a module on purpose and show which breakages its tests let through.
 *
 *     pnpm mutate src/lib/stats-range.ts -- src/lib/__tests__/stats-range.test.ts
 *
 * Each survivor is one edit to the module that every named test still accepts. A
 * survivor that changes what a caller sees is a missing assertion. One that changes
 * nothing a caller sees is not.
 *
 * It works in a private copy, where it installs Stryker, so the checkout and its
 * dependencies stay as they are. It is for logic without a page: the tests run in
 * Node, without the browser setup of the suite.
 */
import { execFileSync } from "node:child_process";
import { cpSync, existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, normalize } from "node:path";

const STRYKER = "10.3.0";
const FRONTEND = join(import.meta.dirname, "..");
const USAGE = "Usage: pnpm mutate <module>... -- <test>...";

export class SelectionError extends Error {}

export interface Selection {
  modules: string[];
  tests: string[];
}

export function select(args: readonly string[], frontend = FRONTEND): Selection {
  const words = args[0] === "--" ? args.slice(1) : args;
  const end = words.indexOf("--");
  const modules = words.slice(0, end === -1 ? undefined : end).map(normalize);
  const tests = end === -1 ? [] : words.slice(end + 1).map(normalize);
  if (modules.length === 0 || tests.length === 0) throw new SelectionError(USAGE);
  const isTest = (path: string) => /\.test\.tsx?$/.test(path);
  for (const path of [...modules, ...tests])
    if (path.startsWith("..") || !existsSync(join(frontend, path)))
      throw new SelectionError(`not a file of the frontend: ${path}`);
  for (const path of modules)
    if (isTest(path) || !/^(src|packages)\/.*\.tsx?$/.test(path))
      throw new SelectionError(`not production code: ${path}`);
  for (const path of tests) if (!isTest(path)) throw new SelectionError(`not a test: ${path}`);
  return { modules, tests };
}

interface Position {
  line: number;
  column: number;
}
interface Mutant {
  status: string;
  replacement?: string;
  location: { start: Position; end: Position };
}
export interface MutationReport {
  files: Record<string, { source: string; mutants: Mutant[] }>;
}

function excerpt(source: string, { start, end }: Mutant["location"]): string {
  const lines = source.split("\n").slice(start.line - 1, end.line);
  lines[lines.length - 1] = lines[lines.length - 1]!.slice(0, end.column - 1);
  lines[0] = lines[0]!.slice(start.column - 1);
  return lines.join(" ").replaceAll(/\s+/g, " ").slice(0, 100);
}

export function summary({ files }: MutationReport): string {
  const entries = Object.entries(files);
  const survivors = entries.flatMap(([file, { source, mutants }]) =>
    mutants
      .filter((mutant) => mutant.status === "Survived")
      .map(
        ({ location, replacement = "" }) =>
          `${file}:${location.start.line}  ${excerpt(source, location)}  ->  ${replacement
            .replaceAll(/\s+/g, " ")
            .slice(0, 100)}`,
      ),
  );
  const all = entries.flatMap(([, { mutants }]) => mutants);
  const uncovered = all.filter((mutant) => mutant.status === "NoCoverage").length;
  return [
    ...survivors,
    `${all.length} edits: ${survivors.length} accepted by the tests, ${uncovered} on lines they never run`,
  ].join("\n");
}

function run({ modules, tests }: Selection): string {
  const copy = mkdtempSync(join(tmpdir(), "printstash-mutate-"));
  try {
    const listed = execFileSync(
      "git",
      ["ls-files", "-z", "--cached", "--others", "--exclude-standard"],
      { cwd: FRONTEND, encoding: "utf8", maxBuffer: 64 * 1024 * 1024 },
    );
    for (const file of listed.split("\0"))
      if (file && existsSync(join(FRONTEND, file)))
        cpSync(join(FRONTEND, file), join(copy, file), { recursive: true });
    const config = "vitest.mutate.config.ts";
    writeFileSync(
      join(copy, config),
      `export default ${JSON.stringify({
        resolve: {
          alias: {
            "@": join(copy, "src"),
            "@printstash/domain": join(copy, "packages/domain/src"),
            "@printstash/ui": join(copy, "packages/ui/src"),
          },
        },
        test: { environment: "node", include: tests },
      })};`,
    );
    writeFileSync(
      join(copy, "stryker.config.json"),
      JSON.stringify({
        inPlace: true,
        testRunner: "vitest",
        plugins: ["@stryker-mutator/vitest-runner"],
        coverageAnalysis: "perTest",
        concurrency: 2,
        reporters: ["json"],
        jsonReporter: { fileName: "mutation.json" },
        mutate: modules,
        vitest: { configFile: config, related: false },
      }),
    );
    const pnpm = (...args: string[]) =>
      execFileSync("pnpm", args, { cwd: copy, stdio: ["ignore", process.stderr, "inherit"] });
    pnpm(
      "add",
      "-D",
      "--prefer-offline",
      `@stryker-mutator/core@${STRYKER}`,
      `@stryker-mutator/vitest-runner@${STRYKER}`,
    );
    pnpm("exec", "stryker", "run");
    // SAFETY: Stryker wrote this file above, in its published report schema.
    const report = JSON.parse(readFileSync(join(copy, "mutation.json"), "utf8")) as MutationReport;
    return summary(report);
  } finally {
    rmSync(copy, { recursive: true, force: true });
  }
}

if (import.meta.main) {
  try {
    console.log(run(select(process.argv.slice(2))));
  } catch (error) {
    if (!(error instanceof SelectionError)) throw error;
    console.error(error.message);
    process.exitCode = 2;
  }
}
