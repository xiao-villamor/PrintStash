/**
 * `pnpm lint:types` rejects the mistakes that only type information shows: a
 * promise nobody waits for, which in a browser test is an assertion that cannot
 * fail, and a closed set with a case nobody handled. Each fixture is linted by the
 * installed Oxlint through the shipped config, and results come from its JSON.
 */
import { spawnSync } from "node:child_process";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { join, resolve } from "node:path";
import { afterAll, beforeAll, describe, expect, it } from "vitest";

const FRONTEND_ROOT = resolve(__dirname, "../..");
const RESULTS = join(FRONTEND_ROOT, "test-results");

const save = "declare function save(): Promise<void>;";
const state = 'type State = "queued" | "running" | "done";';
const page = 'import { expect, type Page } from "@playwright/test";';

const rejected = [
  {
    name: "a browser assertion nobody waits for",
    rule: "no-floating-promises",
    source: `${page}
export async function check(page: Page) { expect(page.getByText("Saved")).toBeVisible(); }`,
  },
  {
    name: "a save nobody waits for",
    rule: "no-floating-promises",
    source: `${save}
export function submit() { save(); }`,
  },
  {
    name: "a closed set with a missing case",
    rule: "switch-exhaustiveness-check",
    source: `${state}
export function label(state: State) {
  switch (state) { case "queued": return "Queued"; case "running": return "Running"; }
}`,
  },
  {
    name: "waiting for values that are not promises",
    rule: "await-thenable",
    source: `export async function sizes(files: File[]) {
  return Promise.all(files.map((file) => file.size));
}`,
  },
] as const;

const accepted = [
  {
    name: "a browser assertion that is waited for",
    source: `${page}
export async function check(page: Page) { await expect(page.getByText("Saved")).toBeVisible(); }`,
  },
  {
    name: "a promise discarded on purpose",
    source: `${save}
export function submit() { void save(); }`,
  },
  {
    name: "a closed set with a stated default",
    source: `${state}
export function label(state: State) {
  switch (state) { case "done": return "Done"; default: return "Open"; }
}`,
  },
  {
    name: "a synchronous act",
    source: `import { act } from "@testing-library/react";
export function settle(clock: { advance(): string }) { act(() => clock.advance()); }`,
  },
] as const;

type Diagnostic = { code: string; filename: string; severity: string };

describe("lintTypes", () => {
  let root: string;
  let found: Map<string, Diagnostic[]>;

  beforeAll(() => {
    mkdirSync(RESULTS, { recursive: true });
    root = mkdtempSync(join(RESULTS, "lint-types-"));
    const files = [...rejected, ...accepted].map(({ name, source }, index) => {
      const file = join(root, `case-${index}.ts`);
      writeFileSync(file, source);
      return { name, file };
    });
    const result = spawnSync(
      join(FRONTEND_ROOT, "node_modules/.bin/oxlint"),
      [
        "--type-aware",
        "-f",
        "json",
        "-c",
        "scripts/oxlint-types.json",
        ...files.map(({ file }) => file),
      ],
      { cwd: FRONTEND_ROOT, encoding: "utf8" },
    );
    if (result.error) throw result.error;
    const report: { number_of_files: number; diagnostics: Diagnostic[] } = JSON.parse(
      result.stdout,
    );
    if (report.number_of_files !== files.length) throw new Error("Oxlint skipped a case");
    found = new Map(
      files.map(({ name, file }) => [
        name,
        report.diagnostics.filter(({ filename }) => resolve(FRONTEND_ROOT, filename) === file),
      ]),
    );
  });

  afterAll(() => rmSync(root, { recursive: true, force: true }));

  it.each(rejected)("rejects $name", ({ name, rule }) => {
    expect(found.get(name)).toEqual([
      expect.objectContaining({ code: `typescript(${rule})`, severity: "error" }),
    ]);
  });

  it.each(accepted)("accepts $name", ({ name }) => {
    expect(found.get(name)).toEqual([]);
  });
});
